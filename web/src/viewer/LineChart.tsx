// SPDX-License-Identifier: Apache-2.0
import { memo, useMemo } from "react";
import {
  extentOf,
  paddedDomain,
  percentAt,
  runsPath,
  scaleLinear,
  ticksPath,
  valueAtPointer,
  type ChartRun,
  type Extent,
} from "./charts";

const WIDTH = 240;
const HEIGHT = 44;
const NO_MARKS: readonly number[] = [];
const NO_SPANS: readonly Extent[] = [];

export type LineChartProps = {
  /** The accessible name, for example "Pitch over time". */
  name: string;
  label: string;
  /** Shown as the label's tooltip. */
  help?: string;
  /** The current value and the range, as text beside the label. */
  now: string;
  range: string;
  /** The whole text alternative: current value, minimum and maximum. */
  summary: string;
  runs: readonly ChartRun[];
  /** The x extent of the whole chart (not only of the data drawn). */
  domain: Extent;
  /** A level line is drawn at least this tall in y units. */
  minSpan: number;
  /** x of the vertical cursor, or null for none. */
  cursor: number | null;
  /** x values marked with a tick on the axis. */
  marks?: readonly number[];
  /** x spans drawn hatched (no data there yet). */
  shaded?: readonly Extent[];
  /** The slider position this chart stands for: the current step and the last one. */
  step: number;
  lastStep: number;
  /** A click or drag at this x. */
  onSeek: (x: number) => void;
  /** Left or right arrow: −1 or +1. */
  onStep: (delta: number) => void;
  /** Home or End: the first or the last step. */
  onJump: (step: number) => void;
};

/**
 * A small line chart with a cursor that doubles as a slider: click or drag to
 * seek, arrow keys to step. The numbers a reader needs are text beside it
 * (`now`, `range`) and in `aria-valuetext`; the picture adds the shape.
 */
function LineChart(props: LineChartProps) {
  const { name, label, help, now, range, summary, runs, domain, minSpan, cursor, step, lastStep } = props;
  const { marks = NO_MARKS, shaded = NO_SPANS, onSeek, onStep, onJump } = props;
  // The paths depend on the data only, so moving the cursor does not rebuild them.
  const paths = useMemo(() => {
    const x = scaleLinear(domain, 0, WIDTH);
    const yDomain = paddedDomain(extentOf(runs.flatMap((run) => run.map((point) => point[1]))), minSpan);
    const y = scaleLinear(yDomain, HEIGHT - 5, 2);
    const zero = yDomain.min < 0 && yDomain.max > 0 ? `M0 ${y(0).toFixed(2)}H${WIDTH}` : null;
    return { zero, line: runsPath(runs, x, y), marks: ticksPath(marks, x, HEIGHT - 4, HEIGHT) };
  }, [runs, marks, domain, minSpan]);
  const seek = (clientX: number, plot: HTMLElement) => {
    const box = plot.getBoundingClientRect();
    onSeek(valueAtPointer(clientX, box.left, box.width, domain));
  };
  return (
    <div className="linechart">
      <p className="linechart-head">
        <span title={help}>{label}</span>
        <span className="num">{range ? `${now} · ${range}` : now}</span>
      </p>
      <div
        className="linechart-plot"
        role="slider"
        tabIndex={0}
        aria-label={name}
        aria-valuemin={0}
        aria-valuemax={lastStep}
        aria-valuenow={step}
        aria-valuetext={summary}
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          event.currentTarget.setPointerCapture(event.pointerId);
          seek(event.clientX, event.currentTarget);
        }}
        onPointerMove={(event) => {
          if (event.currentTarget.hasPointerCapture(event.pointerId)) seek(event.clientX, event.currentTarget);
        }}
        onKeyDown={(event) => {
          const jump = event.key === "Home" ? 0 : event.key === "End" ? lastStep : null;
          const delta = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : null;
          if (jump === null && delta === null) return;
          // The viewer steps on the same keys at the window; this chart takes them while focused.
          event.stopPropagation();
          event.preventDefault();
          if (delta !== null) onStep(delta);
          else if (jump !== null) onJump(jump);
        }}
      >
        {shaded.map((span) => (
          <span
            key={span.min}
            className="linechart-shade"
            style={{ left: `${percentAt(span.min, domain)}%`, width: `${percentAt(span.max, domain) - percentAt(span.min, domain)}%` }}
          />
        ))}
        <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" aria-hidden="true">
          {paths.zero ? <path className="linechart-zero" d={paths.zero} /> : null}
          <path className="linechart-line" d={paths.line} />
          <path className="linechart-marks" d={paths.marks} />
        </svg>
        {cursor === null ? null : <span className="linechart-cursor" style={{ left: `${percentAt(cursor, domain)}%` }} />}
      </div>
    </div>
  );
}

export default memo(LineChart);
