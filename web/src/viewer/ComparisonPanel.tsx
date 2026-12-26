// SPDX-License-Identifier: Apache-2.0
import { useState } from "react";
import { EyeToggle, Menu } from "./controls";
import { LineSample } from "./predictions";
import { STATUS_CHIPS, STATUS_WORDS } from "./predictionLayer";
import type { PredictionRow, RunTag } from "./predictionTypes";
import {
  DIFFERENCES,
  DIFFERENCE_MEANING,
  DIFFERENCE_WORDS,
  SPLIT_SIZE,
  STATUS_LETTERS,
  STATUS_LINES,
  apKeys,
  binLines,
  comparisonOutput,
  defaultApKey,
  differenceIndex,
  frameAt,
  splitBoxes,
  splitExtent,
  tableNumber,
  type BinKind,
  type BoxComparison,
  type Difference,
} from "./boxComparison";
import "./comparisonPanel.css";

type Props = {
  on: boolean;
  onToggle: () => void;
  /** Run A (the run shown in Predictions) and run B (its Compare choice); "" when none. */
  runA: string;
  runB: string;
  doc: BoxComparison | null;
  /** What went wrong, or "" while the answer is on its way or shown. */
  note: string;
  /** The output Predictions follows. */
  agentId: string;
  source: string;
  timeUs: number | null;
  shown: ReadonlySet<Difference>;
  onDifference: (kind: Difference) => void;
  onAllDifferences: () => void;
  split: boolean;
  onSplit: () => void;
  /** The rows of the output drawn in each run at the sample shown; null while they are read. */
  splitA: readonly PredictionRow[] | null;
  splitB: readonly PredictionRow[] | null;
  name: (agentId: string) => string;
};

function Num({ value, empty = false }: { value: number | null; empty?: boolean }) {
  return <td data-value={empty ? "no objects" : value === null ? "" : String(value)}>{empty ? "no objects" : tableNumber(value)}</td>;
}

function BinTable({ kind, lines, apKey }: { kind: BinKind; lines: ReturnType<typeof binLines>; apKey: string }) {
  const title = kind === "distance" ? "By range" : "By occlusion";
  return (
    <div className="payload-table-wrap" role="region" aria-label={`${title}, AP at ${apKey}`} tabIndex={0}>
      <table className={`payload-table comparison-table comparison-${kind}`}>
        <caption>
          {title}: objects and AP@{apKey} of each run per {kind === "distance" ? "distance bin (m)" : "visibility bin"}, B − A, and the
          ground-truth boxes of each class in the bin.
        </caption>
        <thead>
          <tr>
            <th scope="col">Bin</th>
            <th scope="col">Objects A</th>
            <th scope="col">Objects B</th>
            <th scope="col">AP A</th>
            <th scope="col">AP B</th>
            <th scope="col">B − A</th>
            {DIFFERENCES.slice(0, 4).map((item) => (
              <th scope="col" key={item}>{DIFFERENCE_WORDS[item]}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {lines.map((line) => (
            <tr key={line.bin} data-bin={line.bin}>
              <th scope="row">{line.bin}</th>
              <Num value={line.objects.a} />
              <Num value={line.objects.b} />
              <Num value={line.ap.a} empty={line.empty.a} />
              <Num value={line.ap.b} empty={line.empty.b} />
              <Num value={line.delta} />
              {DIFFERENCES.slice(0, 4).map((item) => (
                <Num key={item} value={line.differences[item]} />
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Pane({ tag, runId, rows, extent, index }: {
  tag: RunTag;
  runId: string;
  rows: readonly PredictionRow[];
  extent: ReturnType<typeof splitExtent>;
  index: ReturnType<typeof differenceIndex> | null;
}) {
  const boxes = extent ? splitBoxes(rows, tag, extent, index) : [];
  const said = STATUS_CHIPS.map((chip) => `${boxes.filter((box) => box.chip === chip).length} ${STATUS_WORDS[chip]}`).join(", ");
  return (
    <figure className="comparison-pane" data-run={tag}>
      <figcaption>
        Run {tag}: <span title={runId}>{runId}</span>
      </figcaption>
      <svg viewBox={`0 0 ${SPLIT_SIZE} ${SPLIT_SIZE}`} role="img" aria-label={`Run ${tag} at this sample, seen from above: ${said}`}>
        <rect width={SPLIT_SIZE} height={SPLIT_SIZE} fill="#141414" />
        {boxes.map((box, position) => (
          <g key={position} data-kind={box.kind} data-row={box.row ?? ""} data-status={box.chip} data-difference={box.difference ?? ""}>
            <polygon
              points={box.points}
              fill="none"
              stroke={`var(--eval-${box.chip})`}
              strokeWidth={box.width}
              strokeDasharray={box.dash}
              strokeDashoffset={box.dashOffset}
              opacity={box.opacity}
            />
            <text x={box.label[0]} y={box.label[1]} fill={`var(--eval-${box.chip})`} fontSize="9" textAnchor="middle">
              {box.letter}
            </text>
          </g>
        ))}
      </svg>
    </figure>
  );
}

export default function ComparisonPanel(props: Props) {
  const { on, runA, runB, doc, agentId, source, shown } = props;
  const [chosenKey, setChosenKey] = useState("");
  const output = doc ? comparisonOutput(doc, agentId, source) : null;
  const frame = output ? frameAt(output, props.timeUs) : null;
  const keys = output ? apKeys(output) : [];
  const apKey = keys.includes(chosenKey) ? chosenKey : defaultApKey(keys, doc?.runs.a.display_threshold ?? null);
  const index = doc && props.timeUs !== null ? differenceIndex(doc, props.timeUs) : null;
  const extent = props.splitA && props.splitB ? splitExtent([props.splitA, props.splitB]) : null;
  const status = !runB
    ? "Choose run B in Predictions, Compare: the comparison sets two evaluated runs of this scene against each other box by box."
    : props.note ||
      (doc
        ? `Run A ${runA} against run B ${runB}, output ${props.name(agentId)} ${source}.`
        : "Reading the box comparison of the two runs…");
  // Shown wherever a class is chosen, also beside an output that is not compared: its boxes
  // have no class, so the filter hides them and this says why and how to undo it.
  const drawing =
    shown.size > 0 ? (
      <p className="muted panel-note">
        Drawing only {[...shown].map((item) => DIFFERENCE_WORDS[item].toLowerCase()).join(", ")}: false positives and
        the boxes of outputs only one run has belong to no class, so they are hidden.{" "}
        <button type="button" className="ghost" onClick={props.onAllDifferences}>
          Draw every box
        </button>
      </p>
    ) : null;
  return (
    <details open>
      <summary>Model comparison</summary>
      <div className="stack comparison">
        <EyeToggle on={on} label="Show model comparison" onChange={props.onToggle} />
        {!on ? (
          <p className="muted panel-note">
            Run A against run B on this scene: which ground-truth boxes each run found, a filter that draws one kind of
            difference only, AP by range and occlusion, and the two runs side by side.
          </p>
        ) : (
          <>
            <p className="muted panel-note" role="status">{status}</p>
            {doc && runB
              ? doc.notes.map((note) => (
                  <p key={note} className={note.startsWith("warning:") ? "pred-warning" : "muted panel-note"}>
                    {note}
                  </p>
                ))
              : null}
            {doc && runB && !output ? (
              <p className="muted empty-state">
                Output {props.name(agentId)} {source} is not in both runs, so it is not compared. Choose another output in
                Predictions{doc.outputs.length > 0 ? `: ${doc.outputs.map((item) => `${props.name(item.agent_id)} ${item.source}`).join(", ")}` : ""}.
              </p>
            ) : null}
            {doc && runB && !output ? drawing : null}
            {doc && runB && output ? (
              <>
                <div className="payload-table-wrap" role="region" aria-label="Boxes per difference class" tabIndex={0}>
                  <table className="payload-table comparison-table comparison-classes">
                    <caption>Ground-truth boxes per class. Choose classes to draw only their boxes.</caption>
                    <thead>
                      <tr>
                        <th scope="col">Class</th>
                        <th scope="col">This sample</th>
                        <th scope="col">Scene</th>
                      </tr>
                    </thead>
                    <tbody>
                      {DIFFERENCES.map((item) => (
                        <tr key={item} data-difference={item} aria-current={shown.has(item) ? "true" : undefined}>
                          <th scope="row">
                            <button
                              type="button"
                              className="chip"
                              aria-pressed={shown.has(item)}
                              title={DIFFERENCE_MEANING[item]}
                              onClick={() => props.onDifference(item)}
                            >
                              {DIFFERENCE_WORDS[item]}
                            </button>
                          </th>
                          <Num value={frame ? frame.counts.differences[item] : 0} />
                          <Num value={output.totals.differences[item]} />
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {drawing}
                <div className="payload-table-wrap" role="region" aria-label="Boxes per run in the scene" tabIndex={0}>
                  <table className="payload-table comparison-table comparison-runs">
                    <caption>Each run's boxes in this output over the whole scene.</caption>
                    <thead>
                      <tr>
                        <th scope="col">Run</th>
                        <th scope="col">TP</th>
                        <th scope="col">FP</th>
                        <th scope="col">Miss</th>
                        <th scope="col" title="Ignored ground-truth boxes">
                          Ignored GT
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {(["a", "b"] as const).map((side) => (
                        <tr key={side} data-run={side}>
                          <th scope="row" title={doc.runs[side].run_id}>{side.toUpperCase()}</th>
                          <Num value={output.totals[side].tp} />
                          <Num value={output.totals[side].fp} />
                          <Num value={output.totals[side].miss} />
                          <Num value={output.totals[side].ignored_gt} />
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {keys.length > 1 ? (
                  <Menu
                    id="comparison-threshold"
                    label="AP at"
                    value={apKey}
                    options={keys.map((key) => ({ value: key, label: key }))}
                    onChange={setChosenKey}
                  />
                ) : null}
                <BinTable kind="distance" lines={binLines(output, "distance", apKey)} apKey={apKey} />
                <BinTable kind="occlusion" lines={binLines(output, "occlusion", apKey)} apKey={apKey} />
                {doc.distance_source === "unavailable" ? (
                  <p className="muted panel-note">
                    Distances are unknown for a run without outcomes.json: run <code>coperceive eval run</code> again for it
                    before reading the range table.
                  </p>
                ) : null}
                <ul className="eval-legend comparison-legend" aria-label="Comparison status legend">
                  {STATUS_CHIPS.map((chip) => (
                    <li key={chip} data-status={chip}>
                      <LineSample chip={chip} />
                      <span className="comparison-letter">A</span>
                      <LineSample chip={chip} tag="B" />
                      <span className="comparison-letter">B</span>
                      <span>
                        <strong>{STATUS_LETTERS[chip]}</strong> {STATUS_WORDS[chip]}
                      </span>{" "}
                      {STATUS_LINES[chip]}
                    </li>
                  ))}
                  <li>Run B uses the same lines with the dashes shifted by half a step. In the split view each box carries its letter.</li>
                </ul>
                <EyeToggle on={props.split} label="Show run A and run B side by side" onChange={props.onSplit} />
                {props.split ? (
                  props.splitA && props.splitB ? (
                    <div className="comparison-split" aria-label="Run A and run B side by side" role="group">
                      <Pane tag="A" runId={runA} rows={props.splitA} extent={extent} index={index} />
                      <Pane tag="B" runId={runB} rows={props.splitB} extent={extent} index={index} />
                      {extent ? null : <p className="muted empty-state">No box of this output is drawn at this sample.</p>}
                    </div>
                  ) : (
                    <p className="muted panel-note">Reading the boxes of this sample…</p>
                  )
                ) : null}
              </>
            ) : null}
          </>
        )}
      </div>
    </details>
  );
}
