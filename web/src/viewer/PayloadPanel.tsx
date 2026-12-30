// SPDX-License-Identifier: Apache-2.0
import { useEffect, useMemo, useRef, useState } from "react";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import { agentColors, agentInk } from "./agentPalette";
import { createUpdateGate } from "./charts";
import { Segmented } from "./controls";
import {
  KIND_LABELS,
  PAYLOAD_KINDS,
  boxesFromText,
  csvFileName,
  featuresFromText,
  formatBytes,
  gapPath,
  isPayloadKind,
  isPayloadSizes,
  largestTotal,
  legendNote,
  markInk,
  patternFor,
  payloadCsv,
  payloadOrder,
  readout,
  stackPaths,
  tableRows,
  indexAtRatio,
  type PayloadKind,
  type PayloadPattern,
  type PayloadSizes,
} from "./payloadSizes";
import { agentLabels, type SceneSummary } from "./types";

type Props = {
  /** The scene on screen, or null while none is loaded. */
  summary: SceneSummary | null;
  /** The current sample. */
  index: number;
  /** The run the viewer shows for this scene, null for none, undefined while its run list loads. */
  run: string | null | undefined;
  token: string;
  /** Seek the viewer to a sample. */
  onIndex: (index: number) => void;
};

type Load = { state: "loading" } | { state: "error"; message: string } | { state: "ready"; body: PayloadSizes };

const WIDTH = 240;
const HEIGHT = 64;
const KINDS = PAYLOAD_KINDS.map((value) => ({ value, label: KIND_LABELS[value] }));
const GAP_HEIGHT = 5;
let patternIds = 0;

const SLASH = "M-1 1L1 -1M0 4L4 0M3 5L5 3";
const BACKSLASH = "M-1 3L1 5M0 0L4 4M3 -1L5 1";
/** The line marks of the patterns drawn with strokes, in a 4 × 4 tile. */
const STROKES: Partial<Record<PayloadPattern, string>> = {
  stripes: SLASH,
  grid: "M0 0.5H4M0.5 0V4",
  crosshatch: `${SLASH}${BACKSLASH}`,
  backslash: BACKSLASH,
  lines: "M0 2H4",
};

/** A fill for one agent: its palette colour, with marks in black or white for every slot after the first. */
function Pattern({ id, ink, kind }: { id: string; ink: string; kind: PayloadPattern }) {
  const mark = markInk(ink);
  const strokes = STROKES[kind];
  return (
    <pattern id={id} patternUnits="userSpaceOnUse" width="4" height="4">
      <rect width="4" height="4" fill={ink} />
      {strokes ? <path d={strokes} stroke={mark} strokeWidth="0.9" strokeOpacity="0.65" /> : null}
      {kind === "dots" ? <circle cx="2" cy="2" r="0.9" fill={mark} fillOpacity="0.7" /> : null}
      {kind === "rings" ? <circle cx="2" cy="2" r="1.1" fill="none" stroke={mark} strokeWidth="0.7" strokeOpacity="0.7" /> : null}
    </pattern>
  );
}

function PayloadChart({ summary, run, index, token, onIndex, kind, onKind, table, onTable }: Props & {
  summary: SceneSummary;
  run: string | null;
  kind: PayloadKind;
  onKind: (kind: PayloadKind) => void;
  table: boolean;
  onTable: (open: boolean) => void;
}) {
  const sceneId = summary.scene_id;
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [uid] = useState(() => `payload-${(patternIds += 1)}`);
  useEffect(() => {
    const controller = new AbortController();
    const query = run ? `?run_id=${encodeURIComponent(run)}` : "";
    const settle = (next: Load) => {
      if (!controller.signal.aborted) setLoad(next);
    };
    void (async () => {
      const response = await fetch(`${apiBase()}/api/scenes/${encodeURIComponent(sceneId)}/payload-sizes${query}`, {
        headers: authHeaders(token),
        signal: controller.signal,
      });
      if (!response.ok) {
        settle({ state: "error", message: await errorDetail(response) });
        return;
      }
      const body: unknown = await response.json();
      settle(
        isPayloadSizes(body) && body.scene_id === sceneId
          ? { state: "ready", body }
          : { state: "error", message: "The server's answer was incomplete" },
      );
    })().catch((error: unknown) => settle({ state: "error", message: error instanceof Error ? error.message : "The request failed" }));
    return () => controller.abort();
  }, [sceneId, run, token]);

  // Playback moves `index` at the scene's rate; the cursor and the read-out follow through
  // one gate, at most ten times per second, always ending on the latest sample.
  const [shown, setShown] = useState(index);
  const latest = useRef({ index, onIndex });
  const gateRef = useRef<{ request: () => void } | null>(null);
  useEffect(() => {
    latest.current = { index, onIndex };
  });
  useEffect(() => {
    const gate = createUpdateGate(() => setShown(latest.current.index));
    gateRef.current = gate;
    return () => {
      gate.cancel();
      gateRef.current = null;
    };
  }, []);
  useEffect(() => gateRef.current?.request(), [index]);

  const body = load.state === "ready" ? load.body : null;
  const order = useMemo(() => (body ? payloadOrder(body) : []), [body]);
  const paths = useMemo(() => (body ? stackPaths(body, kind, order, WIDTH, HEIGHT) : []), [body, kind, order]);
  const gaps = useMemo(() => (body ? gapPath(body, kind, WIDTH, GAP_HEIGHT) : ""), [body, kind]);
  const rows = useMemo(() => (body && table ? tableRows(body, kind, order) : []), [body, kind, order, table]);
  const inks = useMemo(() => agentColors(summary.agents), [summary]);
  const names = useMemo(() => agentLabels(summary), [summary]);

  if (load.state === "loading") return <p className="muted payload-state">Measuring what each agent sends…</p>;
  if (load.state === "error" || !body) {
    const message = load.state === "error" ? load.message.replace(/\.$/, "") : "";
    return (
      <p className="payload-error" role="alert">
        Could not measure what the agents send: {message}. Check that the scene is prepared and the server is still running, then
        choose Hide and Show again.
      </p>
    );
  }
  const samples = body.times_us.length;
  const last = Math.max(samples - 1, 0);
  const at = Math.min(Math.max(shown, 0), last);
  const text = readout(body, kind, at, names);
  const measured = body.agents.some((agent) => agent[kind].bytes.some((value) => value !== null));
  const fill = (position: number) => `url(#${uid}-${position})`;
  const step = (next: number) => latest.current.onIndex(Math.min(last, Math.max(0, next)));
  const seek = (clientX: number, plot: HTMLElement) => {
    const box = plot.getBoundingClientRect();
    step(indexAtRatio(box.width > 0 ? (clientX - box.left) / box.width : 0, samples));
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([payloadCsv(body)], { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = csvFileName(sceneId);
    link.click();
    // Let go of the file once the browser has started saving it.
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const tableId = `${uid}-table`;
  return (
    <div className="payload-body" data-kind={kind} data-samples={samples}>
      <Segmented label="Payload" value={kind} options={KINDS} onChange={(value) => isPayloadKind(value) && onKind(value)} />
      <p className="muted payload-from">
        {kind === "boxes" ? boxesFromText(body) : kind === "features" ? featuresFromText(body) : body.serialisations.raw_points.text}
      </p>
      {measured ? <p className="muted payload-scale">Top of the chart: {formatBytes(largestTotal(body, kind))}.</p> : null}
      <div
        className="payload-plot"
        role="slider"
        tabIndex={0}
        aria-label={`${KIND_LABELS[kind]} sent per sample`}
        aria-valuemin={0}
        aria-valuemax={last}
        aria-valuenow={at}
        aria-valuetext={text}
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          event.currentTarget.setPointerCapture(event.pointerId);
          seek(event.clientX, event.currentTarget);
        }}
        onPointerMove={(event) => {
          if (event.currentTarget.hasPointerCapture(event.pointerId)) seek(event.clientX, event.currentTarget);
        }}
        onKeyDown={(event) => {
          const jump = event.key === "Home" ? 0 : event.key === "End" ? last : null;
          const delta = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : null;
          if (jump === null && delta === null) return;
          // The viewer steps on the same keys at the window; this chart takes them while focused.
          event.stopPropagation();
          event.preventDefault();
          step(jump ?? latest.current.index + (delta ?? 0));
        }}
      >
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" aria-hidden="true">
          <defs>
            {order.map((agent, position) => (
              <Pattern key={agent.agent_id} id={`${uid}-${position}`} ink={agentInk(inks, agent.agent_id).css} kind={patternFor(position)} />
            ))}
          </defs>
          {paths.map((path, position) => (path.d ? <path key={path.agentId} className="payload-bar" d={path.d} fill={fill(position)} /> : null))}
        </svg>
        {samples === 0 ? null : <span className="payload-cursor" style={{ left: `${((at + 0.5) / samples) * 100}%` }} />}
      </div>
      <svg className="payload-gaps" viewBox={`0 0 ${WIDTH} ${GAP_HEIGHT}`} preserveAspectRatio="none" aria-hidden="true">
        {gaps ? <path d={gaps} /> : null}
      </svg>
      <ul className="payload-legend" aria-label="Agents, bottom of the bar first">
        {order.map((agent, position) => {
          const note = legendNote(agent, kind);
          return (
            <li key={agent.agent_id} title={agent.agent_id}>
              <svg width="14" height="10" aria-hidden="true">
                <rect width="14" height="10" fill={fill(position)} />
              </svg>
              <span>{names.get(agent.agent_id) ?? agent.agent_id}</span>
              {note ? <span className="payload-missing">{note}</span> : null}
            </li>
          );
        })}
      </ul>
      {gaps ? (
        <p className="muted payload-gap-note">
          <svg width="14" height="10" aria-hidden="true" className="payload-gap-key">
            <rect x="1" y="2" width="12" height="6" />
          </svg>
          Under a bar: some agent is not measured at that sample.
        </p>
      ) : null}
      {measured ? null : <p className="muted">No agent has a measured value of this kind in this scene. The read-out says why.</p>}
      <p className="payload-readout">{text}</p>
      <div className="payload-actions">
        <button type="button" className="ghost" aria-expanded={table} aria-controls={tableId} onClick={() => onTable(!table)}>
          {table ? "Hide table" : "Show table"}
        </button>
        <button type="button" className="ghost" onClick={download}>
          Export CSV
        </button>
      </div>
      {table ? (
        <div className="payload-table-wrap" role="region" aria-label="Table of what agents send" tabIndex={0}>
          <table className="payload-table" id={tableId}>
            <caption>
              {kind === "features"
                ? "Features per sample, in bytes. — is not measured. An agent that receives sends nothing."
                : `${KIND_LABELS[kind]} per sample, in bytes, with what they count. — is not measured.`}
            </caption>
            <thead>
              <tr>
                <th scope="col">Sample</th>
                <th scope="col">Time</th>
                {order.map((agent) => (
                  <th scope="col" key={agent.agent_id}>
                    {names.get(agent.agent_id) ?? agent.agent_id}
                  </th>
                ))}
                <th scope="col">Total</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.sample} aria-current={row.sample - 1 === at ? "true" : undefined}>
                  <th scope="row">{row.sample}</th>
                  <td>{row.time}</td>
                  {row.cells.map((cell, position) => (
                    <td key={order[position]?.agent_id ?? position}>{cell}</td>
                  ))}
                  <td>{row.total}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      <details className="payload-help">
        <summary>What is counted</summary>
        <p>{body.serialisations.raw_points.text}</p>
        <p>{body.serialisations.boxes.text}</p>
        <p>{body.serialisations.features.text}</p>
        <p>
          The three are alternatives and are never added. Not measured: message headers and the link itself. Nothing is sent from
          here: points and boxes are what the stored data would take in these layouts.
        </p>
      </details>
    </div>
  );
}

/**
 * The side-panel section "What agents send": per sample, the bytes of each agent's raw
 * points as stored, of its own boxes, or of the features the run transmitted, stacked by agent. Closed until asked for, and it
 * does no work while closed.
 */
export default function PayloadPanel(props: Props) {
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<PayloadKind>("raw_points");
  const [table, setTable] = useState(false);
  const { summary, run } = props;
  return (
    <section className="side-card payload-card" aria-label="What agents send">
      <h3>
        What agents send
        <button type="button" className="link side-card-action" aria-expanded={open} onClick={() => setOpen((current) => !current)}>
          {open ? "Hide" : "Show"}
        </button>
      </h3>
      {!open ? null : !summary ? (
        <p className="muted">No scene is loaded yet. The chart appears once a scene has loaded.</p>
      ) : run === undefined ? (
        <p className="muted payload-state">Waiting for the scene's prediction runs…</p>
      ) : (
        <PayloadChart
          key={`${summary.scene_id}|${run ?? ""}`}
          {...props}
          summary={summary}
          run={run}
          kind={kind}
          onKind={setKind}
          table={table}
          onTable={setTable}
        />
      )}
    </section>
  );
}
