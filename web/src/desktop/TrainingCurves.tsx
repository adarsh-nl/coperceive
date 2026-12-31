// SPDX-License-Identifier: Apache-2.0
/**
 * The two charts of one training over the same epochs: the training value per step as a solid
 * line, the validation value per epoch as a dashed line with square marks, a ring around the
 * best one. The same numbers are in the tables under them.
 */
import { useState } from "react";
import type { ReactNode } from "react";
import { runsPath, scaleLinear, type Extent } from "../viewer/charts";
import {
  axisTicks,
  clamp,
  curveNotes,
  curveSummary,
  epochDomain,
  noCurveText,
  shortNumber,
  trainRuns,
  validationRuns,
  valueDomain,
  type TrainingCurve,
} from "./curvePlot";
import type { JobWatchStatus } from "./runPlan";

const WIDTH = 720;
const HEIGHT = 210;
const PLOT = { left: 68, right: WIDTH - 12, top: 10, bottom: HEIGHT - 40 };
const small = { fontSize: "12px", fill: "var(--text-subtle)" } as const;

type Scale = (value: number) => number;
type ChartProps = { title: string; summary: string; yName: string; epochs: Extent; values: number[]; children: (x: Scale, y: Scale) => ReactNode };

/** One chart: the frame, both axes with their names, and what `children` draws in it. */
function Chart({ title, summary, yName, epochs, values, children }: ChartProps) {
  const domain = valueDomain(values);
  const x = scaleLinear(epochs, PLOT.left, PLOT.right);
  const level = scaleLinear(domain, PLOT.bottom, PLOT.top);
  // A value too large for the domain (valueDomain) lies on the chart's edge.
  const y = (value: number) => level(clamp(value, domain));
  const middle = (PLOT.top + PLOT.bottom) / 2;
  return (
    <figure style={{ margin: 0 }}>
      <figcaption style={{ fontWeight: 500 }}>{title}</figcaption>
      <svg role="img" aria-label={summary} viewBox={`0 0 ${WIDTH} ${HEIGHT}`} style={{ width: "100%", height: "auto", color: "var(--text)" }}>
        {axisTicks(domain, 5).map((tick) => (
          <g key={`y${tick}`}>
            <path d={`M${PLOT.left} ${y(tick)}H${PLOT.right}`} stroke="var(--line-elevated)" />
            <text x={PLOT.left - 6} y={y(tick) + 4} textAnchor="end" style={small}>{shortNumber(tick)}</text>
          </g>
        ))}
        {axisTicks(epochs, 8).map((tick) => (
          <g key={`x${tick}`}>
            <path d={`M${x(tick)} ${PLOT.bottom}v5`} stroke="var(--text-subtle)" />
            <text x={x(tick)} y={PLOT.bottom + 18} textAnchor="middle" style={small}>{shortNumber(tick)}</text>
          </g>
        ))}
        <path d={`M${PLOT.left} ${PLOT.top}V${PLOT.bottom}H${PLOT.right}`} fill="none" stroke="var(--text-subtle)" />
        <text x={(PLOT.left + PLOT.right) / 2} y={HEIGHT - 5} textAnchor="middle" style={small}>Finished epochs</text>
        <text x={12} y={middle} textAnchor="middle" transform={`rotate(-90 12 ${middle})`} style={small}>{yName}</text>
        {children(x, y)}
      </svg>
    </figure>
  );
}

function CurveTables({ curve, runId }: { curve: TrainingCurve; runId: string }) {
  const names = [...new Set(curve.train.flatMap((step) => Object.keys(step.values)))];
  const table = (label: string, heads: string[], rows: (string | number)[][]) => (
    <table aria-label={label} className="c-sweep-tasks">
      <thead><tr>{heads.map((head) => <th key={head} scope="col">{head}</th>)}</tr></thead>
      <tbody>{rows.map((row) => <tr key={row.slice(0, 2).join("/")}>{row.map((cell, at) => <td key={heads[at]}>{cell}</td>)}</tr>)}</tbody>
    </table>
  );
  return (
    <div role="region" aria-label={`Numbers of the curve of ${runId}`} tabIndex={0} style={{ maxHeight: "320px", overflow: "auto", display: "flex", gap: "12px", flexWrap: "wrap" }}>
      {curve.validation.length > 0
        ? table(
            `Validation values of ${runId}`,
            ["Epoch", `Validation ${curve.metric}`],
            curve.validation.map((point) => [point.epoch, `${shortNumber(point.value)}${point.epoch === curve.best_epoch ? " (best)" : ""}`]),
          )
        : null}
      {curve.train.length > 0
        ? table(
            `Training values of ${runId}`,
            ["Epoch", "Step", ...names.map((name) => `Training ${name}`)],
            curve.train.map((step) => [step.epoch, step.iteration, ...names.map((name) => (name in step.values ? shortNumber(step.values[name]) : "None"))]),
          )
        : null}
    </div>
  );
}

type Props = { curve: TrainingCurve | null; status: JobWatchStatus | null; runId: string; resumeFrom: string };

/** The curve of one training as it was last read, or the sentence that says why there is none. */
export function TrainingCurves({ curve, status, runId, resumeFrom }: Props) {
  const [open, setOpen] = useState(false);
  const none = noCurveText(curve, status);
  if (none !== null || curve === null) return <p className="c-page-note" style={{ margin: 0 }}>{none}</p>;
  const [runs, scoreRuns, epochs] = [trainRuns(curve), validationRuns(curve), epochDomain(curve)];
  const scores = scoreRuns.flat();
  const summary = curveSummary(curve);
  const [trainName, scoreName] = [`Training ${curve.value ?? "value"}`, `Validation ${curve.metric}`];
  return (
    <div role="group" aria-label={`Curve of ${runId}`} style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
      {runs.length > 0 ? (
        <Chart title={`${trainName} per step (solid line)`} summary={summary.train} yName={trainName} epochs={epochs} values={runs.flat().map((point) => point[1])}>
          {(x, y) => <path d={runsPath(runs, x, y)} fill="none" stroke="var(--primary)" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round" />}
        </Chart>
      ) : null}
      {scores.length > 0 ? (
        <Chart title={`${scoreName} per epoch (dashed line, square marks; ring: best, ${curve.better} is better)`} summary={summary.validation} yName={scoreName} epochs={epochs} values={scores.map((point) => point[1])}>
          {(x, y) => (
            <>
              <path d={runsPath(scoreRuns, x, y)} fill="none" stroke="currentColor" strokeWidth={1.6} strokeDasharray="6 4" />
              {scores.map(([epoch, value]) => <rect key={epoch} x={x(epoch) - 3.5} y={y(value) - 3.5} width={7} height={7} fill="currentColor" />)}
              {scores.filter(([epoch]) => epoch === curve.best_epoch).map(([epoch, value]) => (
                <circle key={epoch} cx={x(epoch)} cy={y(value)} r={9} fill="none" stroke="currentColor" strokeWidth={1.6} />
              ))}
            </>
          )}
        </Chart>
      ) : null}
      {curveNotes(curve, resumeFrom).map((note) => <p key={note} className="c-step-note" style={{ margin: 0 }}>{note}</p>)}
      <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
        <summary>The numbers of the curve of {runId}</summary>
        {open ? <CurveTables curve={curve} runId={runId} /> : null}
      </details>
    </div>
  );
}
