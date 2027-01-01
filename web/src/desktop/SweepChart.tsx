// SPDX-License-Identifier: Apache-2.0
/**
 * A scored sweep's chart under its results matrix: the metric the cells show against one of
 * the fault fields, a line per combination of the other ones, and a table of the same numbers.
 * One ink: lines differ by dash and mark, so nothing depends on a colour.
 */
import { useId, useState } from "react";
import { runsPath } from "../viewer/charts";
import { ChartFrame } from "./ChartFrame";
import { valueDomain } from "./curvePlot";
import type { ArrayCell } from "./sweepArrayPlan";
import {
  chartFields,
  chartLines,
  chartNotes,
  chartSummary,
  drawnValues,
  hasNumbers,
  lineRuns,
  lineStyle,
  noChartText,
  pointText,
  type LineMark,
  type SweepLine,
} from "./sweepLines";
import { axisLabel, sweepValues } from "./sweepResults";
import { metricLabel, metricName, scoreFormat, type SweepScores } from "./sweepScores";

/** Each mark around its own middle. */
const MARK_PATHS: Record<LineMark, string> = {
  square: "M-3.5 -3.5h7v7h-7z",
  circle: "M-4 0a4 4 0 1 0 8 0a4 4 0 1 0 -8 0z",
  triangle: "M0 -5L4.6 3.4H-4.6z",
  diamond: "M0 -5.2L5.2 0L0 5.2L-5.2 0z",
};

function Mark({ mark, x, y }: { mark: LineMark; x: number; y: number }) {
  return <path d={MARK_PATHS[mark]} transform={`translate(${x.toFixed(2)} ${y.toFixed(2)})`} fill="currentColor" />;
}

/** The line, a bar from the lowest to the highest seed at each point, and the marks. */
function Line({ line, index, x, y }: { line: SweepLine; index: number; x: (value: number) => number; y: (value: number) => number }) {
  const { dash, mark } = lineStyle(index);
  return (
    <g>
      <path d={runsPath(lineRuns(line), x, y)} fill="none" stroke="currentColor" strokeWidth={1.6} strokeDasharray={dash} />
      {line.points.map(({ x: value, score }) =>
        score ? (
          <g key={value}>
            {score.low < score.high ? (
              <path
                d={`M${x(value) - 4} ${y(score.low)}h8M${x(value)} ${y(score.low)}V${y(score.high)}M${x(value) - 4} ${y(score.high)}h8`}
                fill="none"
                stroke="currentColor"
              />
            ) : null}
            <Mark mark={mark} x={x(value)} y={y(score.mean)} />
          </g>
        ) : null,
      )}
    </g>
  );
}

function Legend({ lines }: { lines: readonly SweepLine[] }) {
  return (
    <ul aria-label="Lines of the chart" style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", gap: "4px 16px", flexWrap: "wrap" }}>
      {lines.map((line, index) => {
        const { dash, mark } = lineStyle(index);
        return (
          <li key={line.name} style={{ display: "flex", gap: "6px", alignItems: "center", overflowWrap: "anywhere" }}>
            <svg aria-hidden="true" width={48} height={14} style={{ flex: "none", color: "var(--text)" }}>
              <path d="M0 7H48" fill="none" stroke="currentColor" strokeWidth={1.6} strokeDasharray={dash} />
              <Mark mark={mark} x={24} y={7} />
            </svg>
            {line.name}
          </li>
        );
      })}
    </ul>
  );
}

function ChartTable({ lines, field, say }: { lines: readonly SweepLine[]; field: string; say: (value: number) => string }) {
  return (
    <div role="region" aria-label="Table of the chart" tabIndex={0} style={{ overflow: "auto" }}>
      <table aria-label="Numbers of the chart" className="c-sweep-tasks">
        <thead>
          <tr>
            <th scope="col">{axisLabel(field)}</th>
            {lines.map((line) => (
              <th key={line.name} scope="col">
                {line.name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {lines[0].points.map((tested, row) => (
            <tr key={tested.x}>
              <th scope="row">{tested.text}</th>
              {lines.map((line) => (
                <td key={line.name} className="c-sweep-score">
                  {pointText(line.points[row], say)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

type Props = {
  cells: ArrayCell[];
  scores: SweepScores;
  /** The place of the metric the matrix shows. */
  metric: number;
  exact: boolean;
  /** The model of a sweep over one model. */
  model: string;
};

export function SweepChart({ cells, scores, metric, exact, model }: Props) {
  const [chosen, setChosen] = useState("");
  const id = useId();
  const values = sweepValues(cells);
  // The page has said in the matrix's place that it cannot read these cells' faults.
  if (values === null) return null;
  const fields = chartFields(values);
  const field = fields.includes(chosen) ? chosen : (fields[0] ?? "");
  const column = cells.map((cell) => scores.cells[cell.index]?.[metric] ?? null);
  const lines = field ? chartLines(values, column, field, model) : [];
  const name = metricLabel(scores.metrics[metric], scores.metrics);
  const none = noChartText(lines, name, fields.length);
  const say = scoreFormat(lines.flatMap((line) => line.points.map((point) => point.score?.mean ?? null)), exact);
  const drawn = drawnValues(lines);
  return (
    <section aria-label="Chart of the scores" style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
      {fields.length > 1 ? (
        <div style={{ display: "flex", gap: "10px", flexWrap: "wrap", alignItems: "center" }}>
          <label htmlFor={id}>Fault field on the horizontal axis</label>
          <select id={id} className="c-select" value={field} onChange={(event) => setChosen(event.target.value)}>
            {fields.map((item) => (
              <option key={item} value={item}>
                {axisLabel(item)}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {none !== null ? (
        <p className="c-page-note" style={{ margin: 0 }}>
          {none}
        </p>
      ) : (
        <>
          <ChartFrame
            title={`${name} against ${axisLabel(field)}`}
            summary={chartSummary(lines, name, field, say)}
            xName={axisLabel(field)}
            yName={metricName(scores.metrics[metric])}
            domain={valueDomain(lines[0].points.map((point) => point.x))}
            values={drawn}
          >
            {(x, y) => lines.map((line, index) => <Line key={line.name} line={line} index={index} x={x} y={y} />)}
          </ChartFrame>
          <Legend lines={lines} />
          {chartNotes(lines, valueDomain(drawn).min).map((note) => (
            <p key={note} className="c-step-note" style={{ margin: 0 }}>
              {note}
            </p>
          ))}
        </>
      )}
      {hasNumbers(lines) ? <ChartTable lines={lines} field={field} say={say} /> : null}
    </section>
  );
}
