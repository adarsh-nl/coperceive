// SPDX-License-Identifier: Apache-2.0
/**
 * The two charts of one training over the same epochs: the training value per step as a solid
 * line, the validation value per epoch as a dashed line with square marks, a ring around the
 * best one. The same numbers are in the tables under them.
 */
import { useState } from "react";
import { runsPath } from "../viewer/charts";
import { ChartFrame } from "./ChartFrame";
import {
  curveNotes,
  curveSummary,
  epochDomain,
  noCurveText,
  shortNumber,
  trainRuns,
  validationRuns,
  type TrainingCurve,
} from "./curvePlot";
import type { JobWatchStatus } from "./runPlan";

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
        <ChartFrame title={`${trainName} per step (solid line)`} summary={summary.train} xName="Finished epochs" yName={trainName} domain={epochs} values={runs.flat().map((point) => point[1])}>
          {(x, y) => <path d={runsPath(runs, x, y)} fill="none" stroke="var(--primary)" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round" />}
        </ChartFrame>
      ) : null}
      {scores.length > 0 ? (
        <ChartFrame title={`${scoreName} per epoch (dashed line, square marks; ring: best, ${curve.better} is better)`} summary={summary.validation} xName="Finished epochs" yName={scoreName} domain={epochs} values={scores.map((point) => point[1])}>
          {(x, y) => (
            <>
              <path d={runsPath(scoreRuns, x, y)} fill="none" stroke="currentColor" strokeWidth={1.6} strokeDasharray="6 4" />
              {scores.map(([epoch, value]) => <rect key={epoch} x={x(epoch) - 3.5} y={y(value) - 3.5} width={7} height={7} fill="currentColor" />)}
              {scores.filter(([epoch]) => epoch === curve.best_epoch).map(([epoch, value]) => (
                <circle key={epoch} cx={x(epoch)} cy={y(value)} r={9} fill="none" stroke="currentColor" strokeWidth={1.6} />
              ))}
            </>
          )}
        </ChartFrame>
      ) : null}
      {curveNotes(curve, resumeFrom).map((note) => <p key={note} className="c-step-note" style={{ margin: 0 }}>{note}</p>)}
      <details open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
        <summary>The numbers of the curve of {runId}</summary>
        {open ? <CurveTables curve={curve} runId={runId} /> : null}
      </details>
    </div>
  );
}
